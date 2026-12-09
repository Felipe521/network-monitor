"""Teste de velocidade pelo ``networkQuality`` do macOS (servidores da Apple).

Motor alternativo, embutido no sistema. Ele só entrega o resultado no fim e não
mede jitter (esse campo fica vazio em vez de estimado).

Para que o teste não pareça parado durante os 20 a 30 s que leva, a vazão ao
vivo é lida dos contadores de bytes da interface deste Mac enquanto o
``networkQuality`` roda. É uma medição real, mas do que passa pela interface: o
número final exibido e gravado é sempre o informado pela Apple.
"""

import json
import logging
import os
import subprocess
import threading
import time
from collections import deque
from typing import Callable, Deque, Optional, Tuple

from ..system import traffic
from .cloudflare import Cancelled, SpeedTestError

log = logging.getLogger(__name__)

BINARY = "/usr/bin/networkQuality"
TIMEOUT_S = 90
SAMPLE_S = 0.4            # passo da leitura dos contadores (o mesmo da grade da curva na interface)
WINDOW_S = 1.2            # janela da vazão ao vivo
ACTIVE_MBPS = 5.0         # abaixo disso a fase ainda não começou (configuração, conexões)


class InterfaceMeter:
    """Vazão recebida e enviada pela interface, numa janela curta, pelos contadores do kernel."""

    def __init__(self, iface: str, read: Callable[[str], Optional[Tuple[int, int]]], window_s: float = WINDOW_S):
        self.iface = iface
        self._read = read
        self._window_s = window_s
        self._samples: Deque[Tuple[float, int, int]] = deque()

    def sample(self, now: Optional[float] = None) -> Optional[Tuple[float, float]]:
        """Lê os contadores e devolve (download, upload) em Mbps, ou None sem leituras suficientes."""
        counters = self._read(self.iface)
        if counters is None:
            return None
        now = time.monotonic() if now is None else now
        self._samples.append((now, counters[0], counters[1]))
        while len(self._samples) > 2 and now - self._samples[1][0] >= self._window_s:
            self._samples.popleft()
        if len(self._samples) < 2:
            return None
        t0, rx0, tx0 = self._samples[0]
        drx, dtx = traffic.delta(rx0, counters[0]), traffic.delta(tx0, counters[1])
        if drx is None or dtx is None or now <= t0:
            self._samples.clear()   # contador reiniciou: recomeça a janela
            self._samples.append((now, counters[0], counters[1]))
            return None
        dt = now - t0
        return drx * 8 / dt / 1e6, dtx * 8 / dt / 1e6


class PhaseTracker:
    """Acompanha as fases do ``networkQuality -s``: primeiro o download, depois o upload."""

    def __init__(self) -> None:
        self.phase: Optional[str] = None
        self.started = 0.0
        self.series = {"download": [], "upload": []}

    def update(self, now: float, down_mbps: float, up_mbps: float) -> Optional[dict]:
        if self.phase != "upload" and up_mbps >= ACTIVE_MBPS and up_mbps > down_mbps:
            self.phase, self.started = "upload", now
        elif self.phase is None and down_mbps >= ACTIVE_MBPS:
            self.phase, self.started = "download", now
        if self.phase is None:
            return None
        t = round(now - self.started, 2)
        mbps = round(down_mbps if self.phase == "download" else up_mbps, 2)
        self.series[self.phase].append((t, mbps))
        return {"phase": self.phase, "progress": None, "mbps": mbps, "t": t, "live_source": "interface"}


def parse_output(text: str) -> dict:
    """Converte o JSON do ``networkQuality -c`` no formato de resultado do monitor."""
    try:
        data = json.loads(text)
    except ValueError:
        raise SpeedTestError("O networkQuality devolveu uma resposta ilegível.")
    down, up = data.get("dl_throughput"), data.get("ul_throughput")
    if not down and not up:
        raise SpeedTestError("O networkQuality não conseguiu medir (%s)."
                             % (data.get("error_domain") or "sem dados de vazão"))
    endpoint = data.get("test_endpoint")
    return {
        "engine": "apple",
        "server": "Apple — %s" % endpoint if endpoint else "Apple (networkQuality)",
        "meta": {"endpoint": endpoint, "responsiveness_rpm": data.get("responsiveness"),
                 "interface": data.get("interface_name")},
        "ping_ms": round(data["base_rtt"], 2) if data.get("base_rtt") is not None else None,
        "jitter_ms": None,
        "download_mbps": round(down / 1e6, 2) if down else None,
        "upload_mbps": round(up / 1e6, 2) if up else None,
        "bytes_down": data.get("dl_bytes_transferred"),
        "bytes_up": data.get("ul_bytes_transferred"),
        "phases": {}, "series": {"download": [], "upload": []}, "warnings": [],
        "method": "modo sequencial (download e depois upload)",
    }


def _stop(proc: subprocess.Popen) -> None:
    """Encerra o networkQuality e espera o processo sair, para não deixar transferência rodando."""
    proc.terminate()
    try:
        proc.wait(3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(3)
    for stream in (proc.stdout, proc.stderr):
        if stream:
            stream.close()


class AppleSpeedTest:
    name = "apple"

    @staticmethod
    def available() -> bool:
        """O ``networkQuality`` só existe no macOS 12 ou mais novo."""
        return os.path.exists(BINARY)

    def __init__(self, on_progress: Optional[Callable[[dict], None]] = None,
                 cancel: Optional[threading.Event] = None, iface: Optional[str] = None,
                 counters: Optional[Callable[[str], Optional[Tuple[int, int]]]] = None,
                 command: Optional[list] = None, timeout_s: float = TIMEOUT_S, **_ignored):
        self.on_progress = on_progress or (lambda _p: None)
        self.cancel = cancel or threading.Event()
        self.iface = iface
        self._counters = counters or traffic.read_counters
        self._command = command or [BINARY, "-s", "-c"]
        self._timeout_s = timeout_s

    def run(self) -> dict:
        self.on_progress({"phase": "preparing", "progress": None})
        try:
            proc = subprocess.Popen(self._command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except OSError as exc:
            raise SpeedTestError("O networkQuality não está disponível neste macOS (%s)." % exc)
        meter = InterfaceMeter(self.iface, self._counters) if self.iface else None
        tracker = PhaseTracker()
        started = time.monotonic()
        if meter:
            meter.sample(started)
        while proc.poll() is None:
            if self.cancel.is_set():
                _stop(proc)
                raise Cancelled()
            if time.monotonic() - started > self._timeout_s:
                _stop(proc)
                raise SpeedTestError("O networkQuality não terminou em %d s." % self._timeout_s)
            time.sleep(SAMPLE_S)
            if meter:
                now = time.monotonic()
                rates = meter.sample(now)
                update = tracker.update(now, *rates) if rates else None
                if update:
                    self.on_progress(update)
        out, err = proc.communicate()
        if proc.returncode != 0 and not out.strip():
            raise SpeedTestError("O networkQuality falhou: %s" % (err.strip() or "código %d" % proc.returncode))
        result = parse_output(out)
        if tracker.series["download"] or tracker.series["upload"]:
            result["series"] = tracker.series
            result["series_source"] = "interface"
        return result
