"""Executa testes de velocidade (manuais e agendados) e guarda os resultados."""

import logging
import threading
import time
from typing import Optional

from .. import stats
from ..storage import now_ms
from .apple import AppleSpeedTest
from .cloudflare import Cancelled, CloudflareSpeedTest, RateLimited, SpeedTestError

log = logging.getLogger(__name__)

ENGINES = {"cloudflare": CloudflareSpeedTest, "apple": AppleSpeedTest}
NO_FALLBACK = ("Neste computador não há motor alternativo (o networkQuality é do macOS); "
               "tente de novo quando a cota liberar.")
ENGINE_LABELS = {"cloudflare": "Cloudflare", "apple": "Apple networkQuality"}
MIN_UPTIME_BEFORE_AUTO_S = 45
RETRY_AFTER_FAILURE_MIN = 15
BLOCK_META_KEY = "cloudflare_blocked_until_ms"


class SpeedTestRunner:
    def __init__(self, engine, settings, storage, bus):
        self._engine = engine          # motor de monitoramento (para sinalizar "link ocupado")
        self._settings = settings
        self._storage = storage
        self._bus = bus
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._cancel = threading.Event()
        self._progress: dict = {}
        self._running = False
        self._last_publish = 0.0
        self._cloudflare_blocked_until = 0.0   # relógio monotônico; cota horária da Cloudflare
        try:   # a cota continua valendo se o monitor for reaberto
            remaining_s = (int(storage.get_meta(BLOCK_META_KEY) or 0) - now_ms()) / 1000.0
        except ValueError:
            remaining_s = 0.0
        if remaining_s > 0:
            self._cloudflare_blocked_until = time.monotonic() + remaining_s

    def _block_cloudflare(self, seconds: float) -> None:
        self._cloudflare_blocked_until = time.monotonic() + seconds
        self._storage.set_meta(BLOCK_META_KEY, str(now_ms() + int(seconds * 1000)))

    # ----------------------------------------------------------------- state
    @property
    def running(self) -> bool:
        return self._running

    def status(self) -> dict:
        cfg = self._settings.get("speedtest")
        last = self._storage.last_speedtest()
        last_ok = last if last and last["status"] == "ok" else self._storage.last_speedtest(only_ok=True)
        next_auto = None
        if cfg["auto_enabled"]:
            base = last["ts"] if last else None
            if base is None:
                next_auto = self._engine.started_at + MIN_UPTIME_BEFORE_AUTO_S * 1000
            else:
                wait_min = cfg["auto_interval_min"]
                if last["status"] != "ok":
                    wait_min = min(wait_min, RETRY_AFTER_FAILURE_MIN)
                next_auto = base + wait_min * 60000
        with self._lock:
            progress = dict(self._progress)
        blocked_s = self._cloudflare_blocked_until - time.monotonic()
        return {"running": self._running, "progress": progress, "last": last, "last_ok": last_ok,
                "auto_enabled": cfg["auto_enabled"], "auto_interval_min": cfg["auto_interval_min"],
                "next_auto_ts": next_auto, "engine": self._engine_name(cfg),
                "engines": ["cloudflare", "apple"] if self._apple_available() else ["cloudflare"],
                "cloudflare_wait_min": max(1, round(blocked_s / 60.0)) if blocked_s > 0 else None}

    @staticmethod
    def _apple_available() -> bool:
        check = getattr(AppleSpeedTest, "available", None)
        return check() if callable(check) else True

    def _engine_name(self, cfg: dict) -> str:
        """Motor configurado, ou a Cloudflare quando o da Apple não existe neste sistema."""
        if cfg["engine"] == "apple" and not self._apple_available():
            return "cloudflare"
        return cfg["engine"]

    # --------------------------------------------------------------- control
    def start(self, trigger: str = "manual") -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._cancel.clear()
            self._progress = {"phase": "preparing", "progress": 0.0, "trigger": trigger}
        self._thread = threading.Thread(target=self._run, args=(trigger,), daemon=True, name="netmon-speedtest")
        self._thread.start()
        return True

    def cancel(self) -> bool:
        if not self._running:
            return False
        self._cancel.set()
        return True

    def maybe_run_auto(self, uptime_s: float) -> None:
        cfg = self._settings.get("speedtest")
        if not cfg["auto_enabled"] or self._running or uptime_s < MIN_UPTIME_BEFORE_AUTO_S:
            return
        if self._engine.tracker.state not in ("online", "unstable"):
            return
        last = self._storage.last_speedtest()
        if last is not None:
            wait_min = cfg["auto_interval_min"]
            if last["status"] != "ok":
                wait_min = min(wait_min, RETRY_AFTER_FAILURE_MIN)
            if now_ms() - last["ts"] < wait_min * 60000:
                return
        log.info("Iniciando teste de velocidade automático.")
        self.start("auto")

    # ------------------------------------------------------------------- run
    def _on_progress(self, update: dict) -> None:
        with self._lock:
            phase_changed = update.get("phase") != self._progress.get("phase")
            if phase_changed:   # nova fase: descarta leituras da anterior, mantém o contexto do teste
                self._progress = {k: self._progress[k] for k in ("trigger", "engine", "note")
                                  if k in self._progress}
            self._progress.update(update)
            payload = dict(self._progress)
        now = time.monotonic()
        if phase_changed or now - self._last_publish >= 0.2:
            self._last_publish = now
            self._bus.publish("speedtest", {"running": True, "progress": payload})

    def _run(self, trigger: str) -> None:
        cfg = self._settings.get("speedtest")
        info = self._engine.netinfo
        started = now_ms()
        engine_name = self._engine_name(cfg)
        row = {"ts": started, "trigger": trigger, "engine": engine_name, "status": "failed",
               "iface": info.get("interface"), "iface_kind": info.get("kind")}
        result = None
        self._engine.mark_busy(True)
        try:
            result = self._execute(engine_name, cfg, row)
        except Cancelled:
            row.update(status="cancelled", error="Teste cancelado.")
            log.info("Teste de velocidade cancelado.")
        except SpeedTestError as exc:
            row["error"] = str(exc)
            log.warning("Teste de velocidade falhou: %s", exc)
        except Exception as exc:  # erro inesperado vira falha registrada, nunca resultado inventado
            row["error"] = "Erro inesperado: %s" % exc
            log.exception("Erro inesperado no teste de velocidade")
        finally:
            self._engine.mark_busy(False)

        if result is not None:
            phases = result.get("phases") or {}
            loaded_down = loaded_up = None
            if phases.get("download"):
                loaded_down = self._storage.loaded_latency(*phases["download"])
            if phases.get("upload"):
                loaded_up = self._storage.loaded_latency(*phases["upload"])
            ok = result.get("download_mbps") is not None and result.get("upload_mbps") is not None
            row.update(
                status="ok" if ok else "partial", engine=result["engine"], server=result["server"],
                download_mbps=result.get("download_mbps"), upload_mbps=result.get("upload_mbps"),
                ping_ms=result.get("ping_ms"), jitter_ms=result.get("jitter_ms"),
                loaded_ping_down_ms=loaded_down, loaded_ping_up_ms=loaded_up,
                bytes_down=result.get("bytes_down"), bytes_up=result.get("bytes_up"),
                detail={"meta": result.get("meta"), "series": result.get("series"),
                        "warnings": result.get("warnings"), "method": result.get("method"),
                        "series_source": result.get("series_source"),
                        "fallback_from": result.get("fallback_from"),
                        "wifi": self._wifi_snapshot()})
        if row["status"] == "cancelled":
            saved = None   # cancelamento não entra no histórico
        else:
            row["ended_ts"] = now_ms()
            row["id"] = self._storage.add_speedtest(row)
            saved = self._storage.last_speedtest()
        with self._lock:
            self._running = False
            self._progress = {}
        self._bus.publish("speedtest", {"running": False, "result": saved, "status": row["status"],
                                        "error": row.get("error")})
        if saved and saved["status"] == "ok":
            log.info("Teste de velocidade: ↓ %.1f Mbps, ↑ %.1f Mbps, ping %s ms (%s).",
                     saved["download_mbps"], saved["upload_mbps"], saved["ping_ms"], saved["server"])
            self._check_expected(saved, cfg)

    def _execute(self, name: str, cfg: dict, row: dict) -> dict:
        if name == "cloudflare" and time.monotonic() < self._cloudflare_blocked_until:
            # Cota ainda em vigor: nem tenta, para não desperdiçar tempo do usuário.
            minutes = max(1, round((self._cloudflare_blocked_until - time.monotonic()) / 60.0))
            return self._fallback("A Cloudflare limitou os testes deste endereço por mais ~%d min." % minutes)
        self._on_progress({"phase": "preparing", "progress": 0.0, "engine": name})
        test = ENGINES[name](duration_s=cfg["duration_s"], connections=cfg["connections"],
                             on_progress=self._on_progress, cancel=self._cancel,
                             iface=self._engine.netinfo.get("interface"))
        try:
            result = test.run()
        except SpeedTestError as exc:
            if isinstance(exc, RateLimited):
                self._block_cloudflare(exc.retry_after_s or 3600)
            if name != "cloudflare":
                raise
            if self._apple_available():
                log.warning("Motor Cloudflare falhou (%s); usando o networkQuality da Apple.", exc)
            return self._fallback(str(exc))
        if result.get("retry_after_s"):
            self._block_cloudflare(result["retry_after_s"])
        return result

    def _fallback(self, reason: str) -> dict:
        """Mede pelo motor da Apple quando a Cloudflare não pode ser usada."""
        if not self._apple_available():
            raise SpeedTestError("%s %s" % (reason.rstrip(), NO_FALLBACK))
        self._on_progress({"phase": "fallback", "progress": None, "engine": "apple", "note": reason})
        try:
            result = AppleSpeedTest(on_progress=self._on_progress, cancel=self._cancel,
                                    iface=self._engine.netinfo.get("interface")).run()
        except SpeedTestError as exc:
            raise SpeedTestError("%s A alternativa (networkQuality) também falhou: %s" % (reason, exc))
        result["fallback_from"] = {"engine": "cloudflare", "error": reason}
        return result

    def _wifi_snapshot(self) -> Optional[dict]:
        w = self._engine.wifi
        if not w:
            return None
        return {"rssi": w.get("rssi"), "tx_rate": w.get("tx_rate"), "band": w.get("band"),
                "channel": w.get("channel")}

    def _check_expected(self, saved: dict, cfg: dict) -> None:
        pct = cfg["min_expected_pct"]
        problems = []
        for label, key, plan in (("download", "download_mbps", cfg["plan_download_mbps"]),
                                 ("upload", "upload_mbps", cfg["plan_upload_mbps"])):
            if plan and saved.get(key) is not None and saved[key] < plan * pct / 100.0:
                problems.append("%s de %s Mbps (%.0f%% dos %s Mbps contratados)"
                                % (label, stats.br(saved[key]), 100.0 * saved[key] / plan, stats.br_g(plan)))
        if not problems:
            return
        note = ""
        wifi = (saved.get("detail") or {}).get("wifi") or {}
        if saved.get("iface_kind") == "wifi":
            note = " O teste foi feito por Wi-Fi"
            if wifi.get("tx_rate"):
                note += " (taxa do enlace: %.0f Mbps)" % wifi["tx_rate"]
            note += "; repita por cabo antes de atribuir o resultado ao provedor."
        self._engine.alerts.emit(
            now_ms(), "speed", "warning",
            "Teste de velocidade abaixo de %d%% do plano: %s.%s" % (pct, "; ".join(problems), note),
            {"speedtest_id": saved.get("id")})
